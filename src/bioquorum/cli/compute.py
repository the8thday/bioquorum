"""Researcher commands for durable project compute jobs."""

import asyncio
import json
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer

from bioquorum.application import compute_jobs as jobs
from bioquorum.application import workspace
from bioquorum.application.controls import ResearchControls
from bioquorum.core.compute import ComputeSpec
from bioquorum.runtime.compute_worker import WorkerProcess

app = typer.Typer(help="Plan and reconcile GPU jobs on a configured worker.")
Project = Annotated[Path, typer.Option("--project", "-C")]


class Operation(StrEnum):
    SUBMIT = "submit"
    INSPECT = "inspect"
    COLLECT = "collect"
    CANCEL = "cancel"


@app.command()
def plan(spec: Path, target: str, project: Project = Path(".")):
    """Freeze a JSON request referencing two existing project CAS objects."""
    controls = ResearchControls(workspace.load(project))
    try:
        request = ComputeSpec.model_validate_json(spec.read_bytes())
        destination = jobs.configured(controls.ws, target)
        typer.echo(asyncio.run(jobs.plan(controls, request, destination)))
    except (ValueError, OSError, LookupError) as exc:
        raise typer.BadParameter("Cannot plan this spec, target or input") from exc


@app.command("list")
def list_jobs(project: Project = Path(".")):
    """List submission identifiers and confirmed states from project events."""
    rows = jobs.all_jobs(ResearchControls(workspace.load(project)))
    typer.echo(
        json.dumps(
            [{k: v[k] for k in ("job_id", "state", "remote_id")} for v in rows.values()], indent=2
        )
    )


@app.command()
def show(job_id: str, project: Project = Path(".")):
    """Inspect the frozen request, environment, reservation and returned files."""
    typer.echo(json.dumps(jobs.show(ResearchControls(workspace.load(project)), job_id), indent=2))


@app.command()
def run(action: Operation, job_id: str, project: Project = Path(".")):
    """Submit, inspect, cancel or collect the same durable job identity."""
    controls = ResearchControls(workspace.load(project))
    try:
        job = jobs.show(controls, job_id)
        dest = jobs.configured(controls.ws, job["target"]["alias"])
        reply = asyncio.run(jobs.operate(controls, job_id, dest, WorkerProcess(dest), action.value))
        typer.echo(json.dumps(reply, indent=2))
    except (ValueError, OSError) as exc:
        raise typer.BadParameter(str(exc)) from None


@app.command()
def attach(job_id: str, session_id: str, project: Project = Path(".")):
    """Open the collected structure and confidence file in a research session."""
    controls = ResearchControls(workspace.load(project))
    try:
        asyncio.run(jobs.attach(controls, job_id, session_id))
    except (ValueError, LookupError) as exc:
        raise typer.BadParameter(str(exc)) from None
    typer.echo(job_id)


@app.command()
def compare(first: str, second: str, project: Project = Path(".")):
    """Compare collected bytes and environment fingerprints of two independent jobs."""
    try:
        summary = jobs.compare(ResearchControls(workspace.load(project)), first, second)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from None
    typer.echo(json.dumps(summary, indent=2))
