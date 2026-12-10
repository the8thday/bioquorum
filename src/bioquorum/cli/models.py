"""Inspect model routes and record explicit project-owner disclosure decisions."""

import asyncio
import json
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from bioquorum.cli.project import ProjectDir, load_project
from bioquorum.core.enums import Classification, ModelRole
from bioquorum.models import ConfigError, Router
from bioquorum.storage.disclosure_audit import calls_for_consent
from bioquorum.storage.events import EventStore

console = Console()
app = typer.Typer(help="Inspect or evaluate model routing.", invoke_without_command=True)


def _project(ctx: typer.Context, project: Path) -> Path:
    source = ctx.get_parameter_source("project")
    if source and source.name == "DEFAULT" and ctx.parent:
        return ctx.parent.params.get("project", project)
    return project


@app.command("eval")
def models_eval(ctx: typer.Context, project: ProjectDir = Path(".")) -> None:
    """Run eight scored requests per eligible model using the configured providers."""
    from bioquorum.application import model_eval, research

    ws = load_project(_project(ctx, project), ctx)
    store = EventStore(ws.database())
    asyncio.run(model_eval.evaluate(ws, store, research.model_client(ws, store)))
    typer.echo(json.dumps(model_eval.results(ws, store), indent=2))


@app.callback()
def models_show(ctx: typer.Context, project: ProjectDir = Path(".")) -> None:
    """Show which model each role uses under this project's classification."""
    if ctx.invoked_subcommand:
        return
    ws = load_project(project, ctx, allow_busy_read=True)
    try:
        router = Router.for_project(ws.models_config(), EventStore(ws.database()), ws.project_id)
    except ConfigError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    table = Table("role", "model chain (first is used)", "family")
    for role in ModelRole:
        routes = router.chain(role, ws.classification)
        table.add_row(
            role.value,
            " -> ".join(str(r.spec) for r in routes) or "[red]none allowed[/red]",
            routes[0].family if routes else "",
        )
    console.print(f"classification: {ws.classification}")
    console.print(table)


def _decision(ctx: typer.Context, project: Path, provider: str, *, grant: bool) -> None:
    ws = load_project(_project(ctx, project), ctx)
    from bioquorum.application import model_consent

    store = EventStore(ws.database())
    try:
        state = model_consent.disclosure_status(ws, store, provider)
        typer.echo(f"{ws.name} ({state['classification']}) · {provider} · {state['endpoint_host']}")
        if grant:
            if not state["permitted_by_config"]:
                raise ValueError("This project exceeds the provider's allowed_classifications.")
            if not state["requires_consent"]:
                typer.echo("This route does not require disclosure consent.")
                return
            if state["granted"]:
                typer.echo(f"Already consented under {state['grant_id']}.")
                return
            typer.echo(
                "All model roles using this provider can send conversation history, "
                "tool results, data summaries and "
                "selected file excerpts. Large raw datasets stay in the kernel. "
                "The provider controls retention. Withdrawal applies to future requests."
            )
            if not typer.get_text_stream("stdin").isatty():
                raise ValueError("Give consent in an interactive terminal or in the workbench.")
            if not typer.confirm("Allow this project to send these data to this provider?"):
                typer.echo("Consent declined.")
                return
        elif not state["can_revoke"]:
            typer.echo("There is no outstanding consent for this provider.")
            return
        result = model_consent.set_disclosure(
            ws,
            store,
            provider,
            grant=grant,
            endpoint_host=state["endpoint_host"],
            classification=Classification(state["classification"]),
            prior_revision=state["revision"],
        )
        verb = "Granted" if grant else "Revoked"
        typer.echo(f"{verb}. Event {result['revision']}")
    except (ValueError, LookupError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc


@app.command("consent")
def consent(ctx: typer.Context, provider: str, project: ProjectDir = Path(".")) -> None:
    """Review the endpoint and grant disclosure consent at the terminal."""
    _decision(ctx, project, provider, grant=True)


@app.command("revoke")
def revoke(ctx: typer.Context, provider: str, project: ProjectDir = Path(".")) -> None:
    """Withdraw disclosure consent for future calls to this provider."""
    _decision(ctx, project, provider, grant=False)


@app.command("disclosures")
def disclosures(ctx: typer.Context, consent_id: str, project: ProjectDir = Path(".")) -> None:
    """List model call attempts recorded under one consent event as JSON."""
    ws = load_project(_project(ctx, project))
    try:
        rows = calls_for_consent(EventStore(ws.database()), ws.project_id, consent_id)
    except LookupError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(rows, indent=2))
