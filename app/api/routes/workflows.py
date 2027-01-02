"""Saved workflows and their runs."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.routes.accounts import session_for
from app.services.computer import service as computer
from app.services.repos.store import get_repo, list_repos
from app.services.workflows import runner, store
from app.services.workflows.draft import draft
from app.services.workflows.types import Run, Schedule, Workflow, WorkflowDraft

router = APIRouter(prefix="/workflows", tags=["workflows"])


class Description(BaseModel):
    text: str = Field(min_length=3, max_length=4000)
    timezone: str = Field(default="UTC", max_length=80)


class Start(BaseModel):
    timezone: str = Field(default="UTC", max_length=80)


class GoOn(BaseModel):
    #: The step the person was shown.
    step: int | None = Field(default=None, ge=0)
    #: How the run stood on their page: "Try again" there is not an OK at a pause.
    status: str | None = Field(default=None, max_length=40)


class Drafted(BaseModel):
    workflow: WorkflowDraft
    #: False when no model could be used and the words became a single step.
    understood: bool
    #: Why no AI worked the steps out, where it is the AI that was missing.
    why: str = ""


class Listed(Workflow):
    last_run: Run | None = None


def _profile(request: Request) -> dict:
    profile = session_for(request)
    if profile is None:
        raise HTTPException(status_code=401, detail="Choose a profile to continue.")
    return profile


def _found[T](thing: T | None, what: str = "workflow") -> T:
    if thing is None:
        raise HTTPException(status_code=404, detail=f"That {what} no longer exists.")
    return thing


def _check(workflow: WorkflowDraft) -> None:
    """Refuse what could only fail later, in words that say what to change."""

    said = False
    for number, step in enumerate(workflow.steps, start=1):
        if step.kind == "project":
            repo = get_repo(step.repo_id) if step.repo_id else None
            if repo is None:
                raise HTTPException(422, f"Choose a folder for step {number}.")
        if step.kind == "note" and not said:
            raise HTTPException(422, f"Step {number} has nothing to save yet. Put it later.")
        said = said or step.kind in {"ask", "web", "app", "project"}
    if not said:
        raise HTTPException(422, "Add a step that does something.")


def _listed(workflow: Workflow) -> Listed:
    runs = store.list_runs(workflow.id, limit=1)
    return Listed(**workflow.model_dump(), last_run=runs[0] if runs else None)


def _known(timezone: str) -> str:
    """The time zone a browser names, or UTC when it is one Neo does not know."""

    try:
        return Schedule(days=[0], time="08:00", timezone=timezone).timezone
    except ValueError:
        return "UTC"


@router.get("")
def list_workflows() -> dict[str, list[Listed]]:
    return {"workflows": [_listed(workflow) for workflow in store.list_workflows()]}


@router.post("/draft")
def draft_workflow(payload: Description) -> Drafted:
    projects = bool(list_repos(limit=1)[0])
    workflow, understood, why = draft(
        payload.text, timezone=_known(payload.timezone), projects=projects,
        apps=not computer.unsupported(),
    )
    return Drafted(workflow=workflow, understood=understood, why=why)


@router.post("", status_code=201)
def create_workflow(payload: WorkflowDraft, request: Request) -> Listed:
    _check(payload)
    saved = _listed(_found(store.save_workflow(payload)))
    runner.nudge(_profile(request))  # a guest's times are only watched once Neo knows of them
    return saved


@router.put("/{workflow_id}")
def change_workflow(workflow_id: str, payload: WorkflowDraft, request: Request) -> Listed:
    _check(payload)
    saved = _listed(_found(store.save_workflow(payload, workflow_id)))
    runner.nudge(_profile(request))
    return saved


@router.delete("/{workflow_id}")
def delete_workflow(workflow_id: str, request: Request) -> dict[str, bool]:
    return {"deleted": runner.forget(_profile(request), workflow_id)}


@router.post("/{workflow_id}/run", status_code=201)
def run_workflow(workflow_id: str, payload: Start, request: Request) -> Run:
    profile = _profile(request)
    workflow = _found(store.get_workflow(workflow_id))
    _check(workflow)
    run = store.start_run(workflow, "click", _known(payload.timezone))
    if run is None:
        raise HTTPException(409, "This workflow is already running.")
    runner.nudge(profile)
    return run


@router.get("/{workflow_id}/runs")
def list_runs(workflow_id: str) -> dict[str, list[Run]]:
    return {"runs": store.list_runs(workflow_id)}


@router.get("/runs/{run_id}")
def read_run(run_id: str) -> Run:
    return _found(store.get_run(run_id), "run")


@router.post("/runs/{run_id}/continue")
def continue_run(run_id: str, request: Request, payload: GoOn | None = None) -> Run:
    """The person's OK at a pause, or another try at the step that failed."""

    try:
        seen = payload or GoOn()
        run = runner.go_on(_profile(request), run_id, seen.step, seen.status)
    except runner.MovedOn:
        raise HTTPException(
            409, "It has gone on since. Look at where it is now first."
        ) from None
    return _found(run, "run")


@router.post("/runs/{run_id}/stop")
def stop_run(run_id: str, request: Request) -> Run:
    return _found(runner.stop(_profile(request), run_id), "run")
