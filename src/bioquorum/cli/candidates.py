"""Researcher commands for the project-wide antibody candidate ledger."""

import asyncio
import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated

import typer

from bioquorum.application import candidates, construct_checks
from bioquorum.application.controls import ResearchControls
from bioquorum.cli.project import ProjectDir, load_project

app = typer.Typer(help="Inspect candidate identity, preparations and sourced measurements.")


@contextmanager
def _controls(project: Path, owner: typer.Context | None = None) -> Iterator[ResearchControls]:
    controls = ResearchControls(load_project(project, owner))
    try:
        yield controls
    except (ValueError, LookupError, OSError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    finally:
        controls.store.db.engine.dispose()


def _print(value: dict) -> None:
    typer.echo(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False))


@app.command("list")
def list_candidates(project: ProjectDir = Path(".")) -> None:
    """List candidate IDs, status and the current edit revision."""
    with _controls(project) as controls:
        ledger = candidates.snapshot(controls)
        _print({"revision": ledger["revision"], "candidates": ledger["candidates"]})


@app.command("show")
def show(candidate_id: str, project: ProjectDir = Path(".")) -> None:
    """Resolve a candidate ID and show its records, sources and history."""
    with _controls(project) as controls:
        _print(candidates.detail(controls, candidate_id))


@app.command("check")
def check(
    ctx: typer.Context,
    construct_id: str,
    scheme: Annotated[str, typer.Option(help="IMGT, Kabat or Chothia")] = "IMGT",
    project: ProjectDir = Path("."),
) -> None:
    """Check a registered construct against its source, without assigning evidence grades."""
    with _controls(project, ctx) as controls:
        command = {
            "construct_id": construct_id,
            "scheme": scheme,
            "prior_revision": candidates.snapshot(controls)["revision"],
        }
        _print(asyncio.run(construct_checks.execute(controls, command)))


@app.command("create")
def create(
    ctx: typer.Context,
    name: str,
    source: Annotated[str, typer.Option(help="Where this candidate was first identified.")],
    project: ProjectDir = Path("."),
) -> None:
    """Register a candidate, including one awaiting sequencing."""
    with _controls(project, ctx) as controls:
        revision = candidates.snapshot(controls)["revision"]
        _print(
            candidates.apply(
                controls,
                {
                    "op": "register_candidate",
                    "name": name,
                    "source": source,
                    "prior_revision": revision,
                },
            )
        )


@app.command("apply")
def apply_command(ctx: typer.Context, command: Path, project: ProjectDir = Path(".")) -> None:
    """Apply one owner edit from a JSON file, using its recorded prior_revision."""
    with _controls(project, ctx) as controls:
        payload = json.loads(command.read_text(encoding="utf-8"))
        if not isinstance(payload, dict) or "prior_revision" not in payload:
            raise ValueError(
                "Supply a JSON object with the prior_revision from 'bq candidate list'."
            )
        _print(candidates.apply(controls, payload))


@app.command("schema")
def schema() -> None:
    """Show the accepted JSON edit types and their fields."""
    _print(candidates.command_schema())


@app.command("measured")
def apply_measured(ctx: typer.Context, command: Path, project: ProjectDir = Path(".")) -> None:
    """Import a report or apply a measured-evidence decision from a JSON file."""
    from bioquorum.application import measured

    with _controls(project, ctx) as controls:
        payload = json.loads(command.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("Supply one JSON command from 'bq candidate measured-schema'.")
        _print(asyncio.run(measured.execute(controls, payload)))


@app.command("measured-schema")
def measured_schema() -> None:
    """List accepted report import and evidence review commands."""
    from bioquorum.application import measured

    _print(measured.command_schema())
