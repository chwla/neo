from __future__ import annotations

import argparse
import sys
import time
from typing import Any

from app.cli import session as cli_session
from app.cli.client import ApiError, ApiUnavailableError, NeoApiClient, NotSignedIn
from app.cli.config import from_args
from app.cli.formatters import emit

# ruff: noqa: E501, E701

EXIT_INPUT = 1
EXIT_UNAVAILABLE = 2
EXIT_API = 3
EXIT_DENIED = 4
#: Same code as a denied confirmation: the command was refused for want of a
#: decision from the person -- here, signing in.
EXIT_NOT_SIGNED_IN = 4
GLOBAL_FLAGS_WITH_VALUE = {"--api", "--api-url", "--timeout", "--profile"}
GLOBAL_FLAGS_BOOL = {"--json", "--no-color"}


def normalize_global_args(argv: list[str]) -> list[str]:
    """Allow global flags either before or after the command path.

    argparse only recognizes top-level options before the selected subcommand.
    The CLI examples intentionally use natural command ordering such as
    `neo status --api-url http://127.0.0.1:8000`, so we move only known global
    flags to the front before parsing. Command-specific flags stay in place.
    """

    prefix: list[str] = []
    rest: list[str] = []
    index = 0
    while index < len(argv):
        token = argv[index]
        if token in GLOBAL_FLAGS_BOOL:
            prefix.append(token)
            index += 1
        elif token in GLOBAL_FLAGS_WITH_VALUE:
            if index + 1 >= len(argv):
                rest.append(token)
                index += 1
            else:
                prefix.extend([token, argv[index + 1]])
                index += 2
        elif any(token.startswith(f"{flag}=") for flag in GLOBAL_FLAGS_WITH_VALUE):
            prefix.append(token)
            index += 1
        else:
            rest.append(token)
            index += 1
    # Preserve the concise documented spelling: `neo bundles import file.zip`.
    if (
        len(rest) >= 3
        and rest[:2] == ["bundles", "import"]
        and rest[2] not in {"validate", "archive", "-h", "--help"}
    ):
        rest.insert(2, "archive")
    if len(rest) >= 3 and rest[:2] == ["commands", "run"] and "--yes" in rest[2:]:
        rest.remove("--yes")
        rest.insert(2, "--yes")
    return prefix + rest


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="neo")
    parser.add_argument("--api", "--api-url", dest="api_url")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")
    parser.add_argument("--no-color", action="store_true")
    parser.add_argument("--timeout", type=float, default=10.0)
    parser.add_argument(
        "--profile",
        help="The profile to sign in as (for `neo login`), by username.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("status")
    sub.add_parser("health")
    login = sub.add_parser("login", help="Sign in to a profile; the session is kept for later commands.")
    login.add_argument(
        "--password-stdin", action="store_true",
        help="Read the password from standard input instead of prompting.",
    )
    sub.add_parser("logout", help="Forget the stored session and end it on the server.")
    sub.add_parser("whoami", help="Show which profile the CLI is signed in as.")

    agents = sub.add_parser("agents")
    agents_sub = agents.add_subparsers(dest="agents_command", required=True)
    agents_sub.add_parser("list")
    show_agent = agents_sub.add_parser("show")
    show_agent.add_argument("agent_id")

    agent = sub.add_parser("agent")
    agent_sub = agent.add_subparsers(dest="agent_command", required=True)
    agent_start = agent_sub.add_parser("start")
    agent_start.add_argument("--objective", required=True)
    agent_start.add_argument("--mode", choices=["plan", "normal", "auto"], default="normal")
    agent_start.add_argument("--project", dest="project_id")
    agent_start.add_argument("--task", dest="task_id")
    agent_start.add_argument("--repo", dest="repo_id")
    agent_sub.add_parser("list")
    for command in ("show", "cancel"):
        item = agent_sub.add_parser(command)
        item.add_argument("session_id")
    agent_events = agent_sub.add_parser("events")
    agent_events.add_argument("session_id")
    agent_events.add_argument("--after", type=int, default=0)
    agent_approve = agent_sub.add_parser("approve")
    agent_approve.add_argument("session_id")
    agent_approve.add_argument("approval_id")
    agent_approve.add_argument(
        "--decision", choices=["allow_once", "allow_always", "reject"], default="allow_once"
    )

    web = sub.add_parser("web")
    web_sub = web.add_subparsers(dest="web_command", required=True)
    web_plan = web_sub.add_parser("plan")
    web_plan.add_argument("query")
    web_run = web_sub.add_parser("run")
    web_run.add_argument("query")
    web_run.add_argument("--mode", default="research")
    web_run.add_argument("--fresh", action="store_true")
    for name in ("show", "sources", "evidence", "conflicts"):
        command = web_sub.add_parser(name)
        command.add_argument("run_id")
    web_sub.add_parser("cache")

    providers = sub.add_parser("providers")
    providers_sub = providers.add_subparsers(dest="providers_command", required=True)
    for command in ("status", "health", "health-check", "requests", "usage", "rate-limits"):
        providers_sub.add_parser(command)
    provider_show = providers_sub.add_parser("show-request")
    provider_show.add_argument("request_id")
    provider_complete = providers_sub.add_parser("complete")
    provider_complete.add_argument("prompt")
    provider_complete.add_argument("--type", dest="request_type", default="chat")
    provider_complete.add_argument("--route", dest="route_name")
    provider_complete.add_argument("--max-tokens", type=int, default=1200)

    evals = sub.add_parser("eval")
    eval_sub = evals.add_subparsers(dest="eval_command", required=True)
    eval_sub.add_parser("suites")
    eval_run = eval_sub.add_parser("run")
    eval_run.add_argument("suite")
    eval_run.add_argument("--max-cases", type=int)
    eval_run.add_argument("--fail-fast", action="store_true")
    eval_sub.add_parser("list")
    for name in ("show", "cases", "report"):
        item = eval_sub.add_parser(name)
        item.add_argument("run_id")
    eval_baseline = eval_sub.add_parser("baseline")
    eval_baseline.add_argument("run_id")
    eval_baseline.add_argument("--name", default="stable")
    eval_compare = eval_sub.add_parser("compare")
    eval_compare.add_argument("run_id")
    eval_compare.add_argument("--baseline")

    workspace = sub.add_parser("workspace")
    workspace_sub = workspace.add_subparsers(dest="workspace_command", required=True)
    wc = workspace_sub.add_parser("create")
    wc.add_argument("--name", required=True)
    wc.add_argument("--goal", required=True)
    wc.add_argument("--scope", default="")
    workspace_sub.add_parser("list")
    for command in (
        "show",
        "plan",
        "graph",
        "timeline",
        "readiness",
        "health",
        "report",
        "index-memory",
    ):
        item = workspace_sub.add_parser(command)
        item.add_argument("workspace_id")
    wl = workspace_sub.add_parser("link")
    wl.add_argument("workspace_id")
    wl.add_argument("--type", required=True)
    wl.add_argument("--id", required=True)

    continuity = sub.add_parser("continuity")
    continuity_sub = continuity.add_subparsers(dest="continuity_command", required=True)
    continuity_sub.add_parser("bundles")
    ce = continuity_sub.add_parser("export")
    ce.add_argument("--type", dest="bundle_type", required=True)
    ce.add_argument("--id", dest="root_entity_id", required=True)
    ce.add_argument("--root-type", default="workspace")
    for command in ("show", "manifest", "references", "validation", "report"):
        item = continuity_sub.add_parser(command)
        item.add_argument("bundle_id")
    cd = continuity_sub.add_parser("import-dry-run")
    cd.add_argument("bundle_path")
    ci = continuity_sub.add_parser("import")
    ci.add_argument("bundle_path")
    ci.add_argument("--mode", default="append")
    continuity_sub.add_parser("validate-references")
    cv = continuity_sub.add_parser("validate-entity")
    cv.add_argument("--type", required=True)
    cv.add_argument("--id", required=True)

    integration = sub.add_parser("integration")
    integration_sub = integration.add_subparsers(dest="integration_command", required=True)
    for command in ("status", "validate", "report", "smoke"):
        integration_sub.add_parser(command)

    research = sub.add_parser("research")
    research_sub = research.add_subparsers(dest="research_command", required=True)
    research_depths = ["quick", "standard", "deep"]
    research_plan = research_sub.add_parser("plan")
    research_plan.add_argument("question")
    research_plan.add_argument("--depth", choices=research_depths, default="standard")
    research_run = research_sub.add_parser("run")
    research_run.add_argument("question")
    research_run.add_argument("--depth", choices=research_depths, default="standard")
    research_run.add_argument(
        "--memory", action="store_true", help="let the run read remembered context"
    )
    research_run.add_argument(
        "--no-wait", action="store_true", help="return the started job instead of waiting"
    )
    research_sub.add_parser("list")
    for command in ("show", "evidence", "claims", "conflicts", "report", "cancel", "refresh"):
        item = research_sub.add_parser(command)
        item.add_argument("job_id")

    memory = sub.add_parser("memory")
    memory_sub = memory.add_subparsers(dest="memory_command", required=True)
    memory_index = memory_sub.add_parser("index")
    memory_index.add_argument("--scope", default="")
    memory_retrieve = memory_sub.add_parser("retrieve")
    memory_retrieve.add_argument("query")
    memory_retrieve.add_argument("--scope", default="")
    memory_retrieve.add_argument("--type", dest="memory_type")
    memory_sub.add_parser("list")
    memory_show = memory_sub.add_parser("show")
    memory_show.add_argument("memory_id")
    memory_sub.add_parser("prune-preview")
    memory_apply = memory_sub.add_parser("prune-apply")
    memory_apply.add_argument("--yes", action="store_true")

    lsp = sub.add_parser("lsp")
    lsp_sub = lsp.add_subparsers(dest="lsp_command", required=True)
    lsp_sub.add_parser("status")
    lsp_sub.add_parser("servers")
    for command in ("start", "stop", "diagnostics"):
        item = lsp_sub.add_parser(command)
        item.add_argument("workspace_id")
    symbols = lsp_sub.add_parser("symbols")
    symbols.add_argument("workspace_id")
    symbols.add_argument("--query", default="")
    for command in ("hover", "definition", "references", "rename-preview"):
        item = lsp_sub.add_parser(command)
        item.add_argument("workspace_id")
        item.add_argument("--file", dest="file_path", required=True)
        item.add_argument("--line", type=int, default=0)
        item.add_argument("--character", type=int, default=0)

    rules = sub.add_parser("rules")
    rules_sub = rules.add_subparsers(dest="rules_command", required=True)
    rules_sub.add_parser("list")
    resolve = rules_sub.add_parser("resolve")
    resolve.add_argument("--project", dest="project_id")
    resolve.add_argument("--repo", dest="repo_id")
    resolve.add_argument("--task", dest="task_id")
    resolve.add_argument("--context", dest="context_type", default="agent")

    tools = sub.add_parser("tools")
    tools_sub = tools.add_subparsers(dest="tools_command", required=True)
    tools_sub.add_parser("list")
    tools_sub.add_parser("calls")
    skills = sub.add_parser("skills")
    skills_sub = skills.add_subparsers(dest="skills_command", required=True)
    skills_sub.add_parser("list")

    tests = sub.add_parser("tests")
    tests_sub = tests.add_subparsers(dest="tests_command", required=True)
    tests_list = tests_sub.add_parser("list")
    tests_list.add_argument("--repo", dest="repo_id", required=True)
    tests_runs = tests_sub.add_parser("runs")
    tests_runs.add_argument("--repo", dest="repo_id")
    tests_run = tests_sub.add_parser("run")
    tests_run.add_argument("command_id")
    tests_run.add_argument("--yes", action="store_true")

    git = sub.add_parser("git")
    git_sub = git.add_subparsers(dest="git_command", required=True)
    git_status = git_sub.add_parser("status")
    git_status.add_argument("repo_id")
    git_checkpoints = git_sub.add_parser("checkpoints")
    git_checkpoints.add_argument("repo_id")
    git_checkpoint = git_sub.add_parser("checkpoint")
    git_checkpoint.add_argument("repo_id")
    git_checkpoint.add_argument("--title", required=True)
    git_checkpoint.add_argument("--message")
    git_checkpoint.add_argument("--yes", action="store_true")

    export = sub.add_parser("export")
    export_sub = export.add_subparsers(dest="export_command", required=True)
    exp_run = export_sub.add_parser("run")
    exp_run.add_argument("run_id")
    exp_run.add_argument("--type", choices=["agent_session"], default="agent_session")
    exp_run.add_argument("--out", required=True)
    exp_task = export_sub.add_parser("task")
    exp_task.add_argument("task_id")
    exp_task.add_argument("--out", required=True)
    github = sub.add_parser("github")
    github_sub = github.add_subparsers(dest="github_command", required=True)
    github_sub.add_parser("connections")
    github_health = github_sub.add_parser("health")
    github_health.add_argument("connection_id")
    for command in ("import-issue", "import-pr"):
        item = github_sub.add_parser(command)
        item.add_argument("connection_id")
        item.add_argument("number", type=int)
    github_task = github_sub.add_parser("create-task")
    github_task.add_argument("item_id")
    github_task.add_argument("--yes", action="store_true")
    github_sub.add_parser("ops")
    bundles = sub.add_parser("bundles")
    bundles_sub = bundles.add_subparsers(dest="bundles_command", required=True)
    bundles_sub.add_parser("list")
    bundle_import = bundles_sub.add_parser("import")
    bundle_import_sub = bundle_import.add_subparsers(dest="bundle_import_command", required=True)
    validate = bundle_import_sub.add_parser("validate")
    validate.add_argument("file")
    import_file = bundle_import_sub.add_parser("archive")
    import_file.add_argument("file")
    import_file.add_argument("--yes", action="store_true")
    context = sub.add_parser("context")
    context_sub = context.add_subparsers(dest="context_command", required=True)
    context_sub.add_parser("summaries")
    context_show = context_sub.add_parser("show")
    context_show.add_argument("summary_id")
    for command in ("preview", "compact"):
        item = context_sub.add_parser(command)
        item.add_argument("scope_type")
        item.add_argument("scope_id")
        item.add_argument("--max-summary-tokens", type=int, default=1200)
        if command == "compact":
            item.add_argument("--yes", action="store_true")
    commands = sub.add_parser("commands")
    commands_sub = commands.add_subparsers(dest="commands_command", required=True)
    commands_sub.add_parser("list")
    commands_show = commands_sub.add_parser("show")
    commands_show.add_argument("run_id")
    for command in ("validate", "propose", "run"):
        item = commands_sub.add_parser(command)
        item.add_argument("workspace_id")
        item.add_argument("--category", choices=["read_only", "test", "build"], default="test")
        item.add_argument("argv", nargs=argparse.REMAINDER)
        if command == "run":
            item.add_argument("--yes", action="store_true")
    tui = sub.add_parser("tui")
    tui.add_argument("--api", dest="tui_api")
    tui.add_argument("--refresh", type=float, default=2.0)
    tui.add_argument("--snapshot", action="store_true")
    tui.add_argument(
        "--view",
        choices=[
            "dashboard",
            "tasks",
            "agent-sessions",
            "agents",
            "commands",
            "context",
            "settings",
        ],
        default="dashboard",
    )
    return parser


def confirm(args, message: str) -> bool:
    if getattr(args, "yes", False):
        return True
    print(message)
    try:
        answer = input("Continue? [y/N] ").strip().lower()
    except EOFError:
        return False
    return answer in {"y", "yes"}


def require_confirm(args, message: str) -> None:
    if not confirm(args, message):
        raise SafetyDenied("Confirmation denied.")


class SafetyDenied(RuntimeError):
    pass


def command_status(client: NeoApiClient) -> dict[str, Any]:
    """Health works without a sign-in; the model details need one and are optional."""

    health = client.get("/api/health")
    result: dict[str, Any] = {"health": health, "signed_in": client.signed_in}
    if client.signed_in:
        try:
            result["llm_providers"] = client.get("/api/llm/providers")
            result["llm_routes"] = client.get("/api/llm/routes")
            result["features"] = client.get("/api/llm/features").get("features", [])
        except NotSignedIn:
            result["signed_in"] = False
            result["note"] = "The stored session has expired. Run `neo login`."
    else:
        result["note"] = "Not signed in. Run `neo login` to see models and routes."
    return result


def command_login(args, client: NeoApiClient) -> dict[str, Any]:
    import getpass

    profiles = client.get("/api/account-profiles")
    listed = profiles.get("profiles", profiles) if isinstance(profiles, dict) else profiles
    if not listed:
        raise ValueError("No profiles exist yet. Create one in the Neo interface first.")
    wanted = (getattr(args, "profile", None) or "").strip()
    if wanted:
        matches = [item for item in listed if item.get("username", "").lower() == wanted.lower()]
        if not matches:
            names = ", ".join(item.get("username", "?") for item in listed)
            raise ValueError(f"No profile named {wanted!r}. Profiles: {names}")
        chosen = matches[0]
    elif len(listed) == 1:
        chosen = listed[0]
    else:
        if not sys.stdin.isatty():
            raise ValueError("Several profiles exist; pass --profile <username>.")
        for index, item in enumerate(listed, start=1):
            print(f"  {index}. {item.get('username')}")
        answer = input("Profile number: ").strip()
        try:
            chosen = listed[int(answer) - 1]
        except (ValueError, IndexError) as exc:
            raise ValueError("That is not one of the listed profiles.") from exc
    if args.password_stdin:
        password = sys.stdin.readline().rstrip("\r\n")
    else:
        password = getpass.getpass(f"Password for {chosen.get('username')}: ")
    if not password:
        raise ValueError("A password is required.")
    cookies = client.cookies_after(
        "POST", f"/api/account-profiles/{chosen['id']}/unlock", {"password": password}
    )
    token = cookies.get("neo_profile_session")
    if not token:
        raise RuntimeError("The server accepted the password but set no session cookie.")
    path = cli_session.save(
        client.base_url, session=token, csrf=cookies.get("neo_csrf", ""), profile=chosen
    )
    return {"signed_in": True, "profile": chosen.get("username"), "session_file": str(path)}


def command_logout(client: NeoApiClient) -> dict[str, Any]:
    ended = False
    if client.signed_in:
        try:
            client.post("/api/account-profiles/session/end", {})
            ended = True
        except (ApiError, ApiUnavailableError):
            ended = False
    cli_session.clear()
    return {"signed_in": False, "server_session_ended": ended}


def handle(args, client: NeoApiClient) -> Any:
    if args.command in {"status", "health"}:
        return command_status(client)
    if args.command == "login":
        return command_login(args, client)
    if args.command == "logout":
        return command_logout(client)
    if args.command == "whoami":
        if not client.signed_in:
            raise NotSignedIn()
        return client.get("/api/account-profiles/session/current")
    if args.command == "agents":
        if args.agents_command == "list":
            return client.get("/api/agents/definitions")
        return client.get(f"/api/agents/definitions/{args.agent_id}")
    if args.command == "agent":
        return handle_agent(args, client)
    if args.command == "web":
        return handle_web(args, client)
    if args.command == "providers":
        return handle_providers(args, client)
    if args.command == "eval":
        return handle_evals(args, client)
    if args.command == "workspace":
        return handle_workspace(args, client)
    if args.command == "continuity":
        return handle_continuity(args, client)
    if args.command == "integration":
        return handle_integration(args, client)
    if args.command == "research":
        return handle_research(args, client)
    if args.command == "memory":
        return handle_memory(args, client)
    if args.command == "lsp":
        return handle_lsp(args, client)
    if args.command == "rules":
        if args.rules_command == "list":
            return client.get("/api/rules/profiles")
        return client.post(
            "/api/rules/resolve",
            {
                "context_type": args.context_type,
                "project_id": args.project_id,
                "repo_id": args.repo_id,
                "task_id": args.task_id,
                "profile_ids": [],
            },
        )
    if args.command == "tools":
        path = "/api/tools/definitions" if args.tools_command == "list" else "/api/tools/calls"
        return client.get(path)
    if args.command == "skills":
        return client.get("/api/skills")
    if args.command == "tests":
        return handle_tests(args, client)
    if args.command == "git":
        return handle_git(args, client)
    if args.command == "export":
        return handle_export(args, client)
    if args.command == "bundles":
        return handle_bundles(args, client)
    if args.command == "github":
        return handle_github(args, client)
    if args.command == "context":
        return handle_context(args, client)
    if args.command == "commands":
        return handle_commands(args, client)
    if args.command == "tui":
        from app.cli.tui import run_tui

        return run_tui(client, snapshot_mode=args.snapshot, view=args.view)
    raise ValueError("Unknown command.")


def handle_agent(args, client: NeoApiClient) -> Any:
    if args.agent_command == "start":
        return client.post(
            "/api/agent-sessions",
            {
                "objective": args.objective,
                "mode": args.mode,
                "project_id": args.project_id,
                "task_id": args.task_id,
                "repo_id": args.repo_id,
            },
        )
    if args.agent_command == "list":
        return client.get("/api/agent-sessions")
    if args.agent_command == "show":
        return client.get(f"/api/agent-sessions/{args.session_id}")
    if args.agent_command == "events":
        return client.get(f"/api/agent-sessions/{args.session_id}/events?after={args.after}")
    if args.agent_command == "approve":
        return client.post(
            f"/api/agent-sessions/{args.session_id}/approvals/{args.approval_id}",
            {"decision": args.decision},
        )
    if args.agent_command == "cancel":
        return client.post(f"/api/agent-sessions/{args.session_id}/cancel")
    raise ValueError("Unknown agent command.")


def handle_web(args, client: NeoApiClient) -> Any:
    if args.web_command == "plan":
        return client.post("/api/web-search/plan", {"query": args.query})
    if args.web_command == "run":
        return client.post(
            "/api/web-search/run",
            {"query": args.query, "mode": args.mode, "freshness_required": args.fresh},
        )
    if args.web_command == "cache":
        return client.get("/api/web-search/cache")
    return client.get(
        f"/api/web-search/runs/{args.run_id}"
        + ("" if args.web_command == "show" else f"/{args.web_command}")
    )


def handle_providers(args, client: NeoApiClient) -> Any:
    command = args.providers_command
    if command == "status":
        return client.get("/api/providers/runtime/status")
    if command == "health":
        return client.get("/api/providers/runtime/health")
    if command == "health-check":
        return client.post("/api/providers/runtime/health-check", {})
    if command == "requests":
        return client.get("/api/providers/runtime/requests")
    if command == "usage":
        return client.get("/api/providers/runtime/usage")
    if command == "rate-limits":
        return client.get("/api/providers/runtime/rate-limits")
    if command == "show-request":
        return client.get(f"/api/providers/runtime/requests/{args.request_id}")
    return client.post(
        "/api/providers/runtime/complete",
        {
            "request_type": args.request_type,
            "route_name": args.route_name,
            "messages": [{"role": "user", "content": args.prompt}],
            "max_tokens": args.max_tokens,
            "metadata": {"created_by": "cli"},
        },
    )


def handle_evals(args, client: NeoApiClient) -> Any:
    command = args.eval_command
    if command == "suites":
        return client.get("/api/evals/suites")
    if command == "list":
        return client.get("/api/evals/runs")
    if command == "run":
        return client.post(
            f"/api/evals/suites/{args.suite}/run",
            {"fixture_mode": True, "max_cases": args.max_cases, "fail_fast": args.fail_fast},
        )
    if command == "baseline":
        return client.post(f"/api/evals/runs/{args.run_id}/set-baseline", {"name": args.name})
    if command == "compare":
        return client.get(
            "/api/evals/compare", query={"run_id": args.run_id, "baseline_id": args.baseline}
        )
    suffix = "" if command == "show" else f"/{command}"
    return client.get(f"/api/evals/runs/{args.run_id}{suffix}")


def handle_workspace(args, client: NeoApiClient) -> Any:
    command = args.workspace_command
    if command == "list":
        return client.get("/api/workspaces")
    if command == "create":
        return client.post(
            "/api/workspaces", {"name": args.name, "goal": args.goal, "scope": args.scope}
        )
    if command == "link":
        return client.post(
            f"/api/workspaces/{args.workspace_id}/link",
            {"entity_type": args.type, "entity_id": args.id},
        )
    if command == "plan":
        return client.post(f"/api/workspaces/{args.workspace_id}/plan", {})
    if command == "index-memory":
        return client.post(f"/api/workspaces/{args.workspace_id}/index-memory", {})
    return client.get(
        f"/api/workspaces/{args.workspace_id}" + ("" if command == "show" else f"/{command}")
    )


def handle_continuity(args, client: NeoApiClient) -> Any:
    command = args.continuity_command
    if command == "bundles":
        return client.get("/api/continuity/bundles")
    if command == "export":
        return client.post(
            "/api/continuity/export",
            {
                "bundle_type": args.bundle_type,
                "root_entity_type": args.root_type,
                "root_entity_id": args.root_entity_id,
            },
        )
    if command == "import-dry-run":
        return client.post("/api/continuity/import/dry-run", {"bundle_path": args.bundle_path})
    if command == "import":
        return client.post(
            "/api/continuity/import", {"bundle_path": args.bundle_path, "mode": args.mode}
        )
    if command == "validate-references":
        return client.post("/api/continuity/validate-references", {})
    if command == "validate-entity":
        return client.post(
            "/api/continuity/validate-entity", {"entity_type": args.type, "entity_id": args.id}
        )
    return client.get(
        f"/api/continuity/bundles/{args.bundle_id}" + ("" if command == "show" else f"/{command}")
    )


def handle_integration(args, client: NeoApiClient) -> Any:
    command = args.integration_command
    if command == "status":
        return client.get("/api/integration/status")
    if command == "report":
        return client.get("/api/integration/report")
    return client.post(f"/api/integration/{command}", {})


_RESEARCH_TERMINAL = {"completed", "failed", "cancelled"}


def handle_research(args, client: NeoApiClient) -> Any:
    command = args.research_command
    if command == "plan":
        return client.post("/api/research/plan", {"question": args.question, "depth": args.depth})
    if command == "run":
        return _start_research(client, args.question, args.depth, args.memory, not args.no_wait)
    if command == "list":
        return client.get("/api/research/list")
    if command == "cancel":
        return client.post(f"/api/research/{args.job_id}/cancel")
    if command == "report":
        return client.get(f"/api/research/{args.job_id}/report")
    job = client.get(f"/api/research/{args.job_id}")
    if command == "refresh":
        return _start_research(client, job["user_query"], job["depth"], False, True)
    if command == "evidence":
        return {"evidence": job.get("evidence", [])}
    if command == "claims":
        return {"claims": job.get("claims", [])}
    if command == "conflicts":
        return {"conflicts": (job.get("trace") or {}).get("contradiction_groups", [])}
    return job


def _start_research(
    client: NeoApiClient, question: str, depth: str, memory: bool, wait: bool
) -> Any:
    started = client.post(
        "/api/research/start",
        {"query": question, "depth": depth, "memory_enabled": memory},
    )
    if not wait:
        return started
    job_id = started["job_id"]
    while True:
        job = client.get(f"/api/research/{job_id}")
        if job.get("status") in _RESEARCH_TERMINAL:
            return job
        time.sleep(3)


def _memory_scope(value: str) -> tuple[str | None, str | None]:
    if not value:
        return None, None
    if ":" not in value:
        raise ValueError("Memory scope must be type:id.")
    return tuple(value.split(":", 1))  # type: ignore[return-value]


def handle_memory(args, client: NeoApiClient) -> Any:
    scope_type, scope_id = _memory_scope(getattr(args, "scope", ""))
    if args.memory_command == "index":
        return client.post("/api/memory/index", {"scope_type": scope_type, "scope_id": scope_id})
    if args.memory_command == "retrieve":
        return client.post(
            "/api/memory/retrieve",
            {
                "query": args.query,
                "scope_type": scope_type,
                "scope_id": scope_id,
                "memory_types": [args.memory_type] if args.memory_type else [],
                "include_score_breakdown": True,
                "created_by": "cli",
            },
        )
    if args.memory_command == "list":
        return client.get("/api/memory")
    if args.memory_command == "show":
        return client.get(f"/api/memory/{args.memory_id}")
    if args.memory_command == "prune-preview":
        return client.post("/api/memory/prune/preview", {})
    if args.memory_command == "prune-apply":
        require_confirm(
            args,
            "Memory pruning deletes only previewed non-protected memories. Use --yes to confirm.",
        )
        return client.post("/api/memory/prune/apply", {"confirm": True})
    raise ValueError("Unknown memory command.")


def handle_lsp(args, client: NeoApiClient) -> Any:
    if args.lsp_command == "status":
        return client.get("/api/lsp/status")
    if args.lsp_command == "servers":
        return client.get("/api/lsp/servers")
    if args.lsp_command == "diagnostics":
        return client.get(f"/api/lsp/workspaces/{args.workspace_id}/diagnostics")
    if args.lsp_command in {"start", "stop"}:
        path = f"/api/lsp/workspaces/{args.workspace_id}/{args.lsp_command}"
        return client.post(path, {"language": "python"})
    action = "workspace-symbols" if args.lsp_command == "symbols" else args.lsp_command
    return client.post(
        f"/api/lsp/workspaces/{args.workspace_id}/{action}",
        {
            "file_path": getattr(args, "file_path", ""),
            "line": getattr(args, "line", 0),
            "character": getattr(args, "character", 0),
            "query": getattr(args, "query", ""),
            "language": "python",
        },
    )


APPROVAL_WARNING = (
    "This action affects only Neo's managed workspace copy.\n"
    "It will not modify the original repository."
)


def handle_tests(args, client: NeoApiClient) -> Any:
    if args.tests_command == "list":
        return client.get(f"/api/test-runner/repos/{args.repo_id}/commands")
    if args.tests_command == "runs":
        return client.get("/api/test-runner/runs", query={"repo_id": args.repo_id})
    if args.tests_command == "run":
        require_confirm(args, "Run this saved test command in Neo's managed workspace copy?")
        return client.post(
            f"/api/test-runner/commands/{args.command_id}/run",
            {"confirm": True},
        )
    raise ValueError("Unknown tests command.")


def handle_git(args, client: NeoApiClient) -> Any:
    if args.git_command == "status":
        return client.get(f"/api/git/repos/{args.repo_id}/status")
    if args.git_command == "checkpoints":
        return client.get(f"/api/git/repos/{args.repo_id}/checkpoints")
    if args.git_command == "checkpoint":
        require_confirm(args, "Create a local checkpoint in Neo's managed workspace copy?")
        return client.post(
            f"/api/git/repos/{args.repo_id}/checkpoints",
            {"title": args.title, "message": args.message, "confirm": True},
        )
    raise ValueError("Unknown git command.")


def handle_export(args, client: NeoApiClient) -> dict[str, str]:
    kind, entity_id = (
        ("agent_session", args.run_id) if args.export_command == "run" else ("task", args.task_id)
    )
    created = client.post(
        "/api/bundles/export",
        {
            "bundle_type": kind,
            "entity_id": entity_id,
            "include_files": True,
            "include_patch_text": True,
            "include_test_output": True,
            "redact_secrets": True,
        },
    )
    bundle = created["bundle"]
    from pathlib import Path

    Path(args.out).write_bytes(client.download(f"/api/bundles/exports/{bundle['id']}/download"))
    return {"exported": args.out, "bundle_id": bundle["id"], "type": kind, "id": entity_id}


def handle_bundles(args, client: NeoApiClient) -> Any:
    if args.bundles_command == "list":
        return {
            "exports": client.get("/api/bundles/exports"),
            "imports": client.get("/api/bundles/imports"),
        }
    from pathlib import Path

    path = Path(args.file)
    data = path.read_bytes()
    if args.bundle_import_command == "validate":
        return client.upload("/api/bundles/import/validate", path.name, data)
    require_confirm(
        args,
        "Archive this bundle as inert data? It will not execute, apply patches, "
        "run tests, or create checkpoints.",
    )
    return client.upload(
        "/api/bundles/import", path.name, data, {"confirm": "true", "mode": "archive_only"}
    )


def handle_github(args, client: NeoApiClient) -> Any:
    if args.github_command == "connections":
        return client.get("/api/github/connections")
    if args.github_command == "ops":
        return client.get("/api/github/operations")
    if args.github_command == "health":
        return client.post(f"/api/github/connections/{args.connection_id}/health")
    if args.github_command in {"import-issue", "import-pr"}:
        path = "issues" if args.github_command == "import-issue" else "pulls"
        return client.post(
            f"/api/github/connections/{args.connection_id}/{path}/{args.number}/import"
        )
    require_confirm(
        args, "Create a Neo task from this imported issue? This does not modify GitHub."
    )
    return client.post(f"/api/github/items/{args.item_id}/create-task")


def handle_context(args, client: NeoApiClient) -> Any:
    if args.context_command == "summaries":
        return client.get("/api/context-memory/summaries")
    if args.context_command == "show":
        return client.get(f"/api/context-memory/summaries/{args.summary_id}")
    payload = {
        "scope_type": args.scope_type,
        "scope_id": args.scope_id,
        "mode": "safe",
        "max_summary_tokens": args.max_summary_tokens,
        "include_events": True,
        "include_files": True,
        "include_tests": True,
        "include_checkpoints": True,
    }
    if args.context_command == "preview":
        return client.post("/api/context-memory/preview", payload)
    require_confirm(
        args,
        "Save a redacted deterministic context summary? It never executes actions "
        "or changes source data.",
    )
    return client.post("/api/context-memory/compact", payload)


def handle_commands(args, client: NeoApiClient) -> Any:
    if args.commands_command == "list":
        return client.get("/api/command-sandbox/runs")
    if args.commands_command == "show":
        return client.get(f"/api/command-sandbox/runs/{args.run_id}")
    command = list(args.argv)
    if command and command[0] == "--":
        command = command[1:]
    payload = {
        "workspace_id": args.workspace_id,
        "command": command,
        "cwd": ".",
        "category": args.category,
        "created_by": "cli",
    }
    if args.commands_command == "validate":
        return client.post("/api/command-sandbox/validate", payload)
    proposed = client.post("/api/command-sandbox/propose", payload)
    if args.commands_command == "propose":
        return proposed
    from app.services.isolation.launch import UNSANDBOXED_EXPOSURE

    require_confirm(
        args,
        "Approve this allowlisted command in Neo's managed workspace?\n  "
        + " ".join(command)
        + f"\n  {UNSANDBOXED_EXPOSURE}",
    )
    client.post(
        f"/api/command-sandbox/runs/{proposed['id']}/approve",
        {"confirm": True, "acknowledge_unsandboxed": True},
    )
    return client.post(f"/api/command-sandbox/runs/{proposed['id']}/execute")


def _client_for(api_url: str, timeout: float) -> NeoApiClient:
    """A client carrying the stored sign-in for ``api_url``, when there is one."""

    stored = cli_session.load(api_url)
    return NeoApiClient(
        api_url,
        timeout=timeout,
        session_token=(stored or {}).get("session"),
        csrf_token=(stored or {}).get("csrf"),
    )


def _tolerant_stdout() -> None:
    """Never die on a character the console cannot show (cp1252 consoles, redirected output)."""

    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass


def main(argv: list[str] | None = None, client: NeoApiClient | None = None) -> int:
    parser = build_parser()
    _tolerant_stdout()
    try:
        parse_argv = normalize_global_args(sys.argv[1:] if argv is None else argv)
        args = parser.parse_args(parse_argv)
        config = from_args(args)
        api_url = getattr(args, "tui_api", None) or config.api_url
        api = client or _client_for(api_url, config.timeout)
        result = handle(args, api)
        if args.command == "tui" and args.snapshot:
            print(result)
            return 0
        if args.command == "tui":
            return int(result or 0)
        emit(result, json_output=args.json)
        return 0
    except KeyboardInterrupt:
        print(file=sys.stderr)
        return 130
    except SafetyDenied as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_DENIED
    except NotSignedIn as exc:
        print(exc.detail, file=sys.stderr)
        return EXIT_NOT_SIGNED_IN
    except ApiUnavailableError as exc:
        print(f"Neo API unavailable: {exc}", file=sys.stderr)
        return EXIT_UNAVAILABLE
    except ApiError as exc:
        print(f"Neo API error ({exc.status}): {exc.detail}", file=sys.stderr)
        return EXIT_API
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_UNAVAILABLE
    except (ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_INPUT


if __name__ == "__main__":
    raise SystemExit(main())
