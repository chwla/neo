from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from app.services.command_sandbox import CommandSandboxService, store
from app.services.command_sandbox.types import ApprovalRequest, CommandRequest
from app.services.repos import store as repos

router = APIRouter(prefix="/command-sandbox", tags=["command-sandbox"])


def service():
    return CommandSandboxService()


def fail(exc):
    raise HTTPException(404 if isinstance(exc, LookupError) else 400, str(exc)) from exc


@router.get("/isolation")
def isolation_state():
    """Whether runs here are sandboxed, and the exposure to show when they are not."""

    from app.services.isolation import launch

    available = launch.sandbox_available()
    return {
        "available": available,
        "exposure": None if available else launch.UNSANDBOXED_EXPOSURE,
    }


def _hidden(workspace_id: str) -> bool:
    repo = repos.get_repo(workspace_id, include_deleted=True, include_copy=True)
    return bool(repo and repo["access"] == repos.COPY)


@router.get("/runs")
def runs(workspace_id: str | None = None, limit: int = Query(100, ge=1, le=200)) -> dict:
    rows = store.list_runs(workspace_id, limit)
    hidden = {key for key in {row["workspace_id"] for row in rows} if _hidden(key)}
    return {"runs": [row for row in rows if row["workspace_id"] not in hidden]}


@router.get("/runs/{run_id}")
def get_run(run_id: str) -> dict:
    item = store.get(run_id)
    if not item or _hidden(item["workspace_id"]):
        raise HTTPException(404, "Command run not found.")
    return {"run": item}


@router.post("/validate")
def validate(request: CommandRequest):
    return service().validate(request)


@router.post("/propose", status_code=201)
def propose(request: CommandRequest) -> dict:
    if _hidden(request.workspace_id):
        raise HTTPException(404, "That folder is not available.")
    return service().propose(request)


@router.post("/runs/{run_id}/approve")
def approve(run_id: str, request: ApprovalRequest):
    get_run(run_id)
    try:
        return service().approve(
            run_id,
            request.confirm,
            approver="user",
            acknowledge_unsandboxed=request.acknowledge_unsandboxed,
        )
    except (LookupError, ValueError) as exc:
        fail(exc)


@router.post("/runs/{run_id}/execute")
def execute(run_id: str):
    get_run(run_id)
    try:
        return service().execute(run_id)
    except (LookupError, ValueError) as exc:
        fail(exc)


@router.post("/runs/{run_id}/cancel")
def cancel(run_id: str):
    get_run(run_id)
    try:
        return service().cancel(run_id)
    except (LookupError, ValueError) as exc:
        fail(exc)
