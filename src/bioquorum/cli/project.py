"""Shared project selection and locking for CLI commands."""

from pathlib import Path
from typing import Annotated

import typer

from bioquorum.application import model_consent
from bioquorum.application import workspace as wsp
from bioquorum.storage.events import EventStore

ProjectDir = Annotated[Path, typer.Option("--project", "-C", help="Project directory")]


def load_project(
    project: Path, owner: typer.Context | None = None, *, allow_busy_read: bool = False
) -> wsp.Workspace:
    try:
        root = wsp.find_root(project)
        if owner is None or root is None:
            return wsp.load(project)
        try:
            owner.with_resource(wsp.project_lock(root))
        except wsp.ProjectBusyError:
            if allow_busy_read:
                return wsp.load(root)
            raise
        ws = wsp.load(root)
        store = EventStore(ws.database())
        try:
            model_consent.reconcile_disclosure_hosts(ws, store)
        finally:
            store.db.engine.dispose()
        return ws
    except wsp.WorkspaceError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
