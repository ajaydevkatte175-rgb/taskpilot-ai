"""Command-line interface: plan a goal, run it with approvals, and look at past runs."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Annotated, Any

import typer
from pydantic import ValidationError
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from . import audit
from .audit import AuditLog
from .executor import (
    ApprovalRequest,
    Decision,
    Executor,
    FaultInjector,
    approve_all,
    deny_all,
)
from .models import Plan, RunRecord, StepResult
from .parser import EXAMPLES, ParseError, parse
from .planner import Planner, PlanningError, check_against_tools
from .store import Store
from .tools import default_registry

app = typer.Typer(
    no_args_is_help=True,
    add_completion=False,
    help="Plan and run workspace tasks from a plain-English goal. Sending, deleting, "
    "sharing and invitations wait for your approval. All services are local mocks.",
)
console = Console(highlight=False)

STATUS_STYLE = {
    "succeeded": "green",
    "failed": "red",
    "rejected": "yellow",
    "skipped": "dim",
}


@app.callback()
def main(
    ctx: typer.Context,
    state_dir: Annotated[
        Path,
        typer.Option(
            "--state-dir",
            envvar="TASKPILOT_STATE_DIR",
            help="Where the mock workspace, run records and audit logs are kept.",
        ),
    ] = Path(".taskpilot"),
) -> None:
    ctx.obj = Store(state_dir)


def _store(ctx: typer.Context) -> Store:
    return ctx.obj


def _short(value: Any, width: int = 60) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    text = " ".join(text.split())
    return text if len(text) <= width else text[: width - 3] + "..."


def digest(output: dict[str, Any] | None, width: int = 56) -> str:
    """A one-line reading of a tool's output: short values as they are, lists as counts,
    nested records by their name or title."""
    if not output:
        return ""
    parts = []
    for key, value in output.items():
        if isinstance(value, dict):
            value = value.get("name") or value.get("title") or value.get("id") or "{...}"
        elif isinstance(value, list):
            short = all(isinstance(v, str) and len(v) < 30 for v in value) and len(value) <= 2
            value = ", ".join(value) if short and value else f"[{len(value)}]"
        text = " ".join(str(value).split())
        parts.append(f"{key}={text[:30] + '...' if len(text) > 33 else text}")
    return _short("  ".join(parts), width)


def _fail(message: str, code: int = 2) -> typer.Exit:
    console.print(f"[red]{escape(message)}[/red]")
    return typer.Exit(code)


# ---------------------------------------------------------------- planning


def _plan_for(goal: str, store: Store) -> tuple[Plan, dict]:
    workspace = store.load_workspace()
    try:
        spec = parse(goal)
        plan = Planner(workspace.now, workspace.owner.name).plan(goal, spec)
    except (ParseError, PlanningError) as exc:
        raise _fail(str(exc)) from None
    return plan, spec.model_dump()


def _print_plan(plan: Plan, spec: dict | None) -> None:
    registry = default_registry()
    if spec:
        fields = ", ".join(f"{k}={v}" for k, v in spec.items() if k != "intent")
        console.print(f"[bold]{spec['intent']}[/bold]  {escape(fields)}")
    table = Table(show_edge=False, pad_edge=False)
    for column in ("level", "step", "tool", "arguments", "approval"):
        table.add_column(column)
    for number, level in enumerate(plan.levels(), start=1):
        for step_id in level:
            step = plan.step(step_id)
            gated = step.tool in registry and registry.get(step.tool).needs_approval
            table.add_row(
                str(number),
                step.id,
                step.tool,
                escape(_short(step.args)),
                "[yellow]needed[/yellow]" if gated else "",
            )
    console.print(table)


@app.command()
def plan(
    ctx: typer.Context,
    goal: Annotated[str, typer.Argument(help="What you want done, in plain English.")],
    as_json: Annotated[bool, typer.Option("--json", help="Print the plan as JSON.")] = False,
) -> None:
    """Show the plan for a goal without running anything."""
    plan, spec = _plan_for(goal, _store(ctx))
    if as_json:
        typer.echo(plan.model_dump_json(indent=2))
    else:
        _print_plan(plan, spec)


# ----------------------------------------------------------------- running


def ask_in_terminal(request: ApprovalRequest) -> Decision:
    lines = []
    for key, value in request.preview.items():
        if isinstance(value, str) and "\n" in value:
            body = "\n".join(f"    {line}" for line in value.splitlines())
            lines.append(f"[bold]{key}[/bold]:\n{escape(body)}")
        elif isinstance(value, list):
            items = "\n".join(f"    - {escape(str(v))}" for v in value) or "    (none)"
            lines.append(f"[bold]{key}[/bold]:\n{items}")
        else:
            lines.append(f"[bold]{key}[/bold]: {escape(str(value))}")
    title = f"Approve step '{request.step_id}': {request.tool.title} ({request.tool.name})"
    console.print(Panel("\n".join(lines), title=escape(title), title_align="left"))
    try:
        approved = typer.confirm("Go ahead?", default=False)
    except typer.Abort:  # no input to read (piped or closed): treat as a no
        console.print()
        return Decision(False, "no answer from the terminal")
    return Decision(approved, "terminal")


def _print_step(result: StepResult) -> None:
    style = STATUS_STYLE[result.status]
    detail = result.error if result.status != "succeeded" else digest(result.output)
    tries = f" ({result.attempts} attempts)" if result.attempts > 1 else ""
    console.print(
        f"[{style}]{result.status:<9}[/{style}] {result.step_id:<13} "
        f"{escape(detail or '')}{escape(tries)}"
    )


@app.command()
def run(
    ctx: typer.Context,
    goal: Annotated[str | None, typer.Argument(help="What you want done.")] = None,
    plan_file: Annotated[
        Path | None, typer.Option("--plan-file", help="Run a plan saved with 'plan --json'.")
    ] = None,
    yes: Annotated[bool, typer.Option("--yes", help="Approve every step that asks.")] = False,
    deny: Annotated[bool, typer.Option("--deny", help="Refuse every step that asks.")] = False,
    flaky: Annotated[
        float, typer.Option(help="Make this share of tool calls fail, to see retries.")
    ] = 0.0,
    seed: Annotated[int, typer.Option(help="Seed for --flaky.")] = 0,
) -> None:
    """Plan a goal and run it, asking before anything is sent, deleted or shared."""
    store = _store(ctx)
    if yes and deny:
        raise _fail("--yes and --deny can't be used together")
    if (goal is None) == (plan_file is None):
        raise _fail("give a goal or --plan-file, not both")
    if not 0 <= flaky < 1:
        raise _fail("--flaky must be at least 0 and below 1")

    registry = default_registry()
    spec = None
    if plan_file is not None:
        try:
            plan = Plan.model_validate_json(plan_file.read_text(encoding="utf-8"))
        except (OSError, ValidationError) as exc:
            raise _fail(f"can't use {plan_file}: {exc}") from None
    else:
        plan, spec = _plan_for(goal, store)
    problems = check_against_tools(plan, registry)
    if problems:
        raise _fail("the plan can't run:\n" + "\n".join(f"- {p}" for p in problems))

    workspace = store.load_workspace()
    run_id = store.new_run_id()
    log = AuditLog(run_id, store.audit_path(run_id))
    approver = approve_all if yes else deny_all if deny else ask_in_terminal
    executor = Executor(
        registry,
        workspace,
        approver,
        log,
        faults=FaultInjector(flaky, seed) if flaky else None,
        on_step=_print_step,
    )
    console.print(f"[dim]run {run_id}[/dim]")
    record = executor.run(plan, goal=goal or plan.goal, spec=spec)
    store.save_workspace(workspace)
    store.save_run(record)
    style = STATUS_STYLE[record.status]
    console.print(f"\n[{style}]{record.status}[/{style}]  details: taskpilot show {run_id}")
    raise typer.Exit(0 if record.status == "succeeded" else 1)


# --------------------------------------------------------------- reviewing


def _find_run(store: Store, run_id: str) -> RunRecord:
    if run_id == "last":
        runs = store.runs()
        if not runs:
            raise _fail("no runs yet")
        return runs[0]
    try:
        return store.load_run(run_id)
    except FileNotFoundError as exc:
        raise _fail(str(exc)) from None


@app.command()
def history(
    ctx: typer.Context,
    limit: Annotated[int, typer.Option(help="How many runs to list.")] = 20,
) -> None:
    """List past runs, newest first."""
    runs = _store(ctx).runs()[:limit]
    if not runs:
        console.print('No runs yet. Try: taskpilot run "' + EXAMPLES[0] + '"')
        return
    table = Table(show_edge=False, pad_edge=False)
    for column in ("run", "status", "steps ok", "goal"):
        table.add_column(column)
    for record in runs:
        ok = sum(r.status == "succeeded" for r in record.results)
        style = STATUS_STYLE[record.status]
        table.add_row(
            record.run_id,
            f"[{style}]{record.status}[/{style}]",
            f"{ok}/{len(record.results)}",
            escape(_short(record.goal, 50)),
        )
    console.print(table)


@app.command()
def show(
    ctx: typer.Context,
    run_id: Annotated[str, typer.Argument(help="A run id, or 'last'.")] = "last",
) -> None:
    """Show what each step of a run did."""
    store = _store(ctx)
    record = _find_run(store, run_id)
    style = STATUS_STYLE[record.status]
    console.print(f"[bold]{escape(record.goal)}[/bold]")
    console.print(f"run {record.run_id}  [{style}]{record.status}[/{style}]")
    table = Table(show_edge=False, pad_edge=False)
    for column in ("step", "tool", "status", "tries", "approved by", "result"):
        table.add_column(column)
    for r in record.results:
        s = STATUS_STYLE[r.status]
        result = r.error if r.status != "succeeded" else digest(r.output, 50)
        table.add_row(r.step_id, r.tool, f"[{s}]{r.status}[/{s}]", str(r.attempts or ""),
                      r.approved_by or "", escape(result or ""))  # fmt: skip
    console.print(table)
    path = store.audit_path(record.run_id)
    if path.exists():
        entries = audit.read(path)
        problem = audit.verify(entries)
        state = "intact" if problem is None else f"[red]broken: {escape(problem)}[/red]"
        console.print(f"audit log: {len(entries)} entries, chain {state}  ({path})")


@app.command()
def verify(
    ctx: typer.Context,
    run_id: Annotated[str, typer.Argument(help="A run id, or 'last'.")] = "last",
) -> None:
    """Check that a run's audit log hasn't been edited since it was written."""
    store = _store(ctx)
    record = _find_run(store, run_id)
    path = store.audit_path(record.run_id)
    if not path.exists():
        raise _fail(f"no audit log at {path}", code=1)
    entries = audit.read(path)
    problem = audit.verify(entries)
    if problem is not None:
        raise _fail(f"audit log for {record.run_id} has been changed: {problem}", code=1)
    console.print(f"[green]intact[/green]: {len(entries)} entries, every hash matches")


# --------------------------------------------------------------- workspace


@app.command()
def state(ctx: typer.Context) -> None:
    """Show the mock workspace: unread mail, sent mail, upcoming events, shares."""
    ws = _store(ctx).load_workspace()
    console.print(
        f"[bold]{escape(ws.owner.name)}[/bold] <{ws.owner.email}>  now {ws.now:%a %d %b %Y %H:%M}"
    )

    unread = [e for e in ws.emails if e.unread and not e.trashed]
    console.print(f"\n[bold]Unread ({len(unread)})[/bold]")
    for e in unread:
        console.print(f"  {e.received:%d %b}  {escape(e.sender):<28} {escape(e.subject)}")
    trashed = sum(e.trashed for e in ws.emails)
    if trashed:
        console.print(f"  ({trashed} in trash)")

    console.print(f"\n[bold]Sent ({len(ws.sent)})[/bold]")
    for m in ws.sent:
        console.print(f"  {escape(', '.join(m.to))}: {escape(m.subject)}")

    upcoming = sorted((e for e in ws.events if e.end > ws.now), key=lambda e: e.start)
    console.print(f"\n[bold]Upcoming events ({len(upcoming)})[/bold]")
    for e in upcoming:
        console.print(f"  {e.start:%a %d %b %H:%M}-{e.end:%H:%M}  {escape(e.title)}")

    shared = [f for f in ws.files if f.shared_with]
    if shared:
        console.print("\n[bold]Shared files[/bold]")
        for f in shared:
            people = ", ".join(f"{who} ({role})" for who, role in f.shared_with.items())
            console.print(f"  {escape(f.name)}: {escape(people)}")


@app.command()
def reset(
    ctx: typer.Context,
    everything: Annotated[
        bool, typer.Option("--all", help="Also delete run records and audit logs.")
    ] = False,
) -> None:
    """Put the mock workspace back to its starting state."""
    store = _store(ctx)
    store.reset()
    if everything:
        for folder in (store.runs_dir, store.audit_dir):
            if folder.exists():
                shutil.rmtree(folder)
    console.print(
        f"Workspace reset in {store.root}"
        + (" (runs and audit logs removed)" if everything else "")
    )


@app.command()
def tools(
    as_json: Annotated[bool, typer.Option("--json", help="Print MCP tool definitions.")] = False,
) -> None:
    """List the tools a plan can use."""
    registry = default_registry()
    if as_json:
        typer.echo(registry.schemas_json())
        return
    table = Table(show_edge=False, pad_edge=False)
    for column in ("tool", "changes data", "approval", "what it does"):
        table.add_column(column)
    for tool in registry:
        table.add_row(
            tool.name,
            "" if tool.annotations.read_only else "yes",
            "[yellow]needed[/yellow]" if tool.needs_approval else "",
            tool.description,
        )
    console.print(table)


@app.command()
def examples() -> None:
    """Goals to try."""
    for goal in EXAMPLES:
        typer.echo(goal)
